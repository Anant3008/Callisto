from contextlib import closing
from datetime import datetime, timedelta, timezone
from math import asin, cos, radians, sin, sqrt
from os import environ
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, ValidationError, model_validator
from skyfield.api import EarthSatellite
from skyfield.jpllib import SpiceKernel

from callisto.astronomy.orbit import Observer, VisibilityWindow, satellite_windows
from callisto.conditions.weather import ForecastDataError
from callisto.planning.tonight import (
    TonightRequest, TonightResponse, ViewingEvent, _MIN_VIEWING_DURATION,
    evaluate_window, open_ephemeris, utc_now,
)
from callisto.providers.celestrak import OrbitalDataError, parse_iss_csv
from callisto.providers.iss_cache import iss_cache_path, iss_valid_interval
from callisto.providers.open_meteo import ForecastUnavailableError, fetch_cloud_forecast
from callisto.providers.skyglow import artificial_skyglow

_PASS_SEARCH_MARGIN = timedelta(minutes=15)
_PASS_MATCH_TOLERANCE = timedelta(seconds=60)
_MAX_PASS_LEAD = timedelta(hours=30)
_MIN_GAIN = 10
_EARTH_RADIUS_KM = 6371.0088


class NearbyRequest(TonightRequest):
    pass_start: AwareDatetime
    radius_km: float = Field(default=50, gt=0, le=100)
    setup_seconds: int = Field(default=60, ge=0, le=1800)


class PilotSite(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    travel_seconds: int = Field(gt=0, le=7200)
    opens_at: AwareDatetime
    closes_at: AwareDatetime

    @model_validator(mode="after")
    def validate_access(self):
        if self.closes_at <= self.opens_at:
            raise ValueError("Site closing must follow opening")
        return self


class PilotCatalog(BaseModel):
    origin: TonightRequest
    sites: list[PilotSite] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def validate_site_ids(self):
        if len({site.id for site in self.sites}) != len(self.sites):
            raise ValueError("Site IDs must be unique")
        return self


class RecommendedSite(BaseModel):
    id: str
    name: str
    distance_km: float
    travel_seconds: int


class NearbyEvidenceNote(BaseModel):
    candidate_id: str
    check: str
    status: str
    verdict_status: Literal["likely_open", "likely_closed", "uncertain"] | None = None
    summary: str = ""
    hours_text: str = ""
    parking_note: str = ""
    sightline_note: str = ""
    evidence_quote: str = ""
    source_url: str | None = None


class NearbyResponse(BaseModel):
    status: Literal["go", "stay_home", "insufficient_data", "no_coverage", "pass_unavailable"]
    source: Literal["pilot", "discovery"] = "pilot"
    site: RecommendedSite | None = None
    departure_time: datetime | None = None
    ready_time: datetime | None = None
    home_event: ViewingEvent | None = None
    event: ViewingEvent | None = None
    score_gain: int | None = None
    evidence: list[NearbyEvidenceNote] = Field(default_factory=list)


def load_pilot_catalog() -> PilotCatalog | None:
    path = environ.get("CALLISTO_NEARBY_CATALOG")
    if not path:
        return None
    try:
        return PilotCatalog.model_validate_json(Path(path).read_bytes())
    except (OSError, ValidationError):
        return None


def _distance_km(first: Observer, second: Observer) -> float:
    a, b = radians(first.latitude_deg), radians(second.latitude_deg)
    delta_lon = radians(second.longitude_deg - first.longitude_deg)
    haversine = sin((b - a) / 2) ** 2 + cos(a) * cos(b) * sin(delta_lon / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * asin(sqrt(min(1.0, haversine)))


def _eligible_iss_windows(
    satellite: EarthSatellite, observer: Observer, start: datetime, end: datetime,
    ephemeris: SpiceKernel,
) -> list[VisibilityWindow]:
    minimum_duration = _MIN_VIEWING_DURATION["ISS"]
    if end - start < minimum_duration:
        return []
    return [
        window for window in satellite_windows(satellite, observer, start, end, ephemeris)
        if window.end - window.start >= minimum_duration
    ]


def _iss_options(
    satellite: EarthSatellite, observer: Observer, start: datetime, end: datetime,
    ephemeris: SpiceKernel,
) -> list[ViewingEvent]:
    windows = _eligible_iss_windows(satellite, observer, start, end, ephemeris)
    if not windows:
        return []
    try:
        forecast = fetch_cloud_forecast(observer, windows[0].start, windows[-1].end)
    except (ForecastUnavailableError, ForecastDataError):
        forecast = None
    skyglow = artificial_skyglow(observer) if forecast else None
    return [
        evaluate_window("ISS", window, observer, ephemeris, satellite, forecast, skyglow)
        for window in windows
    ]


def _matches_origin(selection: TonightRequest, catalog: PilotCatalog) -> bool:
    return (selection.latitude, selection.longitude) == (
        catalog.origin.latitude, catalog.origin.longitude
    )


def mark_nearby_availability(selection: TonightRequest, forecast: TonightResponse) -> None:
    passes = [event for event in forecast.events if event.target == "ISS"]
    if not passes:
        return
    catalog = load_pilot_catalog()
    if catalog is None or not _matches_origin(selection, catalog):
        return
    for event in passes:
        event.nearby_available = any(
            site.opens_at < event.window_end and site.closes_at > event.window_start
            for site in catalog.sites
        )
    forecast.nearby_available = any(event.nearby_available for event in passes)


def plan_nearby(selection: NearbyRequest) -> NearbyResponse:
    catalog = load_pilot_catalog()
    use_pilot = catalog is not None and _matches_origin(selection, catalog)
    discovered = None
    if not use_pilot:
        from callisto.planning.discovery import DiscoveryUnavailable, Point, discover_shortlist

        try:
            discovered = discover_shortlist(
                Point(selection.latitude, selection.longitude), use_cache=True,
            )
        except DiscoveryUnavailable:
            return NearbyResponse(status="no_coverage", source="discovery")

    now = utc_now()
    anchor = selection.pass_start.astimezone(timezone.utc)
    batch = _load_iss_pass(anchor, now)
    if batch is None:
        return NearbyResponse(status="pass_unavailable", source="pilot" if use_pilot else "discovery")
    satellite, start, end = batch

    home = Observer(selection.latitude, selection.longitude)
    setup = timedelta(seconds=selection.setup_seconds)
    home_ready = now + setup
    try:
        with closing(open_ephemeris()) as ephemeris:
            occurrence = _matching_iss_window(satellite, home, start, end, ephemeris, anchor, now)
            if occurrence is None:
                return NearbyResponse(status="pass_unavailable", source="pilot" if use_pilot else "discovery")
            home_events = _iss_options(
                satellite, home, max(home_ready, occurrence.start), occurrence.end, ephemeris
            )
            if use_pilot:
                assert catalog is not None
                return _compare_sites(
                    catalog, selection, home, satellite, ephemeris, home_events, now, start, end, setup
                )
            assert discovered is not None
            return _compare_discovered_sites(
                discovered, selection, home, satellite, ephemeris, home_events, now, start, end, setup
            )
    except ValueError:
        return NearbyResponse(status="pass_unavailable", source="pilot" if use_pilot else "discovery")


def _load_iss_pass(
    anchor: datetime, now: datetime,
) -> tuple[EarthSatellite, datetime, datetime] | None:
    if anchor < now - _PASS_SEARCH_MARGIN or anchor > now + _MAX_PASS_LEAD:
        return None
    start, end = anchor - _PASS_SEARCH_MARGIN, anchor + _PASS_SEARCH_MARGIN
    try:
        satellite = parse_iss_csv(iss_cache_path().read_bytes())
    except (OSError, OrbitalDataError):
        return None
    epoch = satellite.epoch.utc_datetime()
    interval = iss_valid_interval(epoch, now, start, end)
    if interval is None or not interval[0] <= anchor < interval[1]:
        return None
    return satellite, *interval


def _matching_iss_window(
    satellite: EarthSatellite, observer: Observer, start: datetime, end: datetime,
    ephemeris: SpiceKernel, anchor: datetime, now: datetime,
) -> VisibilityWindow | None:
    # A refreshed orbit can shift the old window start in either direction.
    occurrences = satellite_windows(satellite, observer, start, end, ephemeris)
    return min(
        (window for window in occurrences
         if window.end > now
         and window.start - _PASS_MATCH_TOLERANCE <= anchor < window.end + _PASS_MATCH_TOLERANCE),
        key=lambda window: (
            max(window.start - anchor, anchor - window.end, timedelta()),
            abs(window.start - anchor),
        ),
        default=None,
    )


def _compare_sites(
    catalog: PilotCatalog, selection: NearbyRequest, home: Observer, satellite: EarthSatellite,
    ephemeris: SpiceKernel, home_events: list[ViewingEvent], now: datetime,
    start: datetime, end: datetime, setup: timedelta,
) -> NearbyResponse:
    home_complete = [event for event in home_events if event.observability.data_status == "complete"]
    if not home_complete:
        return NearbyResponse(status="insufficient_data", home_event=next(iter(home_events), None))
    baseline = max(home_complete, key=lambda event: event.observability.score)
    options = []
    uncertain = False
    for site in catalog.sites:
        observer = Observer(site.latitude, site.longitude)
        distance = _distance_km(home, observer)
        if not 0 < distance <= selection.radius_km:
            continue
        arrival = now + timedelta(seconds=site.travel_seconds)
        ready = max(arrival, site.opens_at.astimezone(timezone.utc)) + setup
        accessible_until = min(end, site.closes_at.astimezone(timezone.utc))
        for event in _iss_options(satellite, observer, max(start, ready), accessible_until, ephemeris):
            if event.observability.data_status != "complete":
                uncertain = True
                continue
            gain = event.observability.score - baseline.observability.score
            if gain > _MIN_GAIN and event.observability.poor_viewing_reason is None:
                options.append((gain, site, distance, event))
    options.sort(key=lambda option: (-option[0], option[1].travel_seconds, option[1].id, option[3].look_time))
    for gain, site, distance, event in options:
        departure = utc_now()
        arrival = departure + timedelta(seconds=site.travel_seconds)
        ready = max(arrival, site.opens_at.astimezone(timezone.utc)) + setup
        # Keep the recommendation only if the entire interval we scored is still reachable.
        if event.scored_from is None or ready > event.scored_from:
            continue
        return NearbyResponse(
            status="go", site=RecommendedSite(id=site.id, name=site.name, distance_km=distance,
                                              travel_seconds=site.travel_seconds),
            departure_time=departure, ready_time=ready, home_event=baseline, event=event, score_gain=gain,
        )
    return NearbyResponse(status="insufficient_data" if uncertain else "stay_home", home_event=baseline)


def _preview_travel_seconds(preview: dict) -> int | None:
    status = preview.get("travel_status")
    route_key = "walking_route" if status == "walkable" else "driving_route" if status == "drivable" else None
    if route_key is None:
        return None
    route = preview.get(route_key)
    if not isinstance(route, dict) or route.get("status") != "routed":
        return None
    seconds = route.get("seconds")
    return round(seconds) if isinstance(seconds, (int, float)) and seconds >= 0 else None


def _compare_discovered_sites(
    discovered: dict,
    selection: NearbyRequest,
    home: Observer,
    satellite: EarthSatellite,
    ephemeris: SpiceKernel,
    home_events: list[ViewingEvent],
    now: datetime,
    start: datetime,
    end: datetime,
    setup: timedelta,
) -> NearbyResponse:
    from callisto.planning.discovery import run_site_evidence
    from callisto.planning.site_scoring import BatchScore, ScoredSite, ScoringPoint, apply_evidence

    home_complete = [
        event for event in home_events
        if event.observability.score is not None and event.observability.transparency_factor is not None
    ]
    if not home_complete:
        return NearbyResponse(
            status="insufficient_data", source="discovery", home_event=next(iter(home_events), None),
        )
    baseline = max(home_complete, key=lambda event: event.observability.score)
    require_skyglow = baseline.observability.skyglow_factor is not None

    options = []
    uncertain = False
    previews_by_id: dict[str, dict] = {}
    for preview in discovered.get("candidates", []):
        travel_seconds = _preview_travel_seconds(preview)
        if travel_seconds is None:
            continue
        observer = Observer(preview["latitude"], preview["longitude"])
        distance = _distance_km(home, observer)
        if not 0 < distance <= selection.radius_km:
            continue
        ready = now + timedelta(seconds=travel_seconds) + setup
        for event in _iss_options(satellite, observer, max(start, ready), end, ephemeris):
            obs = event.observability
            if obs.score is None or obs.transparency_factor is None or (require_skyglow and obs.skyglow_factor is None):
                uncertain = True
                continue
            gain = obs.score - baseline.observability.score
            if gain > _MIN_GAIN and event.observability.poor_viewing_reason is None:
                previews_by_id[preview["id"]] = preview
                options.append((gain, travel_seconds, preview, distance, event))

    if not options:
        return NearbyResponse(
            status="insufficient_data" if uncertain else "stay_home",
            source="discovery",
            home_event=baseline,
        )

    options.sort(key=lambda item: (-item[0], item[1], item[2]["id"], item[4].look_time))
    top_by_id: dict[str, tuple[int, int, dict, float, ViewingEvent]] = {}
    for item in options:
        site_id = item[2]["id"]
        if site_id not in top_by_id:
            top_by_id[site_id] = item
        if len(top_by_id) >= 2:
            break

    top_scored = []
    top_previews = []
    for gain, _, preview, _, event in top_by_id.values():
        point = ScoringPoint(
            id=preview["id"],
            latitude=preview["latitude"],
            longitude=preview["longitude"],
            kind=preview["kind"],
            travel_status=preview["travel_status"],
        )
        top_scored.append(ScoredSite(
            id=point.id,
            status="needs_verification",
            event=event,
            score_gain=gain,
            next_checks=point.verification_checks(),
        ))
        top_previews.append(preview)

    batch = BatchScore(status="ranked", home_event=baseline, sites=top_scored)
    evidence_run = run_site_evidence(batch, top_previews, use_cache=True)
    ranked_batch = apply_evidence(batch, evidence_run.attempts)
    site_status = {site.id: site.status for site in ranked_batch.sites}

    notes = [
        NearbyEvidenceNote(
            candidate_id=attempt.candidate_id,
            check=attempt.check,
            status=attempt.status,
            verdict_status=attempt.verdict.status if attempt.verdict else None,
            summary=attempt.verdict.summary if attempt.verdict else "",
            hours_text=attempt.verdict.hours_text if attempt.verdict else "",
            parking_note=attempt.verdict.parking_note if attempt.verdict else "",
            sightline_note=attempt.verdict.sightline_note if attempt.verdict else "",
            evidence_quote=attempt.verdict.evidence_quote if attempt.verdict else "",
            source_url=(
                str(attempt.verdict.source_url) if attempt.verdict
                else (str(attempt.sources[0].url) if attempt.sources else None)
            ),
        )
        for attempt in evidence_run.attempts
    ]

    for site in ranked_batch.sites:
        if site.status == "verified_closed":
            continue
        item = top_by_id.get(site.id)
        if item is None:
            continue
        gain, travel_seconds, preview, distance, event = item
        departure = utc_now()
        ready = departure + timedelta(seconds=travel_seconds) + setup
        if event.scored_from is None or ready > event.scored_from:
            continue
        return NearbyResponse(
            status="go",
            source="discovery",
            site=RecommendedSite(
                id=preview["id"],
                name=preview["name"],
                distance_km=distance,
                travel_seconds=travel_seconds,
            ),
            departure_time=departure,
            ready_time=ready,
            home_event=baseline,
            event=event,
            score_gain=gain,
            evidence=[note for note in notes if note.candidate_id == preview["id"]] or notes,
        )

    # Check if any remaining lower-ranked non-closed options exist beyond top 2.
    for gain, travel_seconds, preview, distance, event in options:
        if site_status.get(preview["id"]) == "verified_closed" or preview["id"] in top_by_id:
            continue
        departure = utc_now()
        ready = departure + timedelta(seconds=travel_seconds) + setup
        if event.scored_from is None or ready > event.scored_from:
            continue
        return NearbyResponse(
            status="go",
            source="discovery",
            site=RecommendedSite(
                id=preview["id"],
                name=preview["name"],
                distance_km=distance,
                travel_seconds=travel_seconds,
            ),
            departure_time=departure,
            ready_time=ready,
            home_event=baseline,
            event=event,
            score_gain=gain,
            evidence=notes,
        )

    return NearbyResponse(
        status="insufficient_data" if uncertain else "stay_home",
        source="discovery",
        home_event=baseline,
        evidence=notes,
    )
