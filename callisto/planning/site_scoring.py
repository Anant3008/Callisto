"""Compare unverified candidate points for one upcoming ISS pass."""

from contextlib import closing
from datetime import datetime, timezone
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from callisto.astronomy.orbit import Observer
from callisto.conditions.weather import ForecastDataError
from callisto.planning.nearby import (
    _MIN_GAIN, _eligible_iss_windows, _load_iss_pass, _matching_iss_window,
)
from callisto.planning.tonight import ViewingEvent, evaluate_window, open_ephemeris, utc_now
from callisto.providers.open_meteo import ForecastUnavailableError, fetch_cloud_forecasts
from callisto.providers.skyglow import artificial_skyglow

VerificationCheck = Literal["event_time_access", "local_sightline", "observation_point", "parking", "route"]


class SiteEvidenceNote(BaseModel):
    check: str
    status: str
    verdict_status: Literal["likely_open", "likely_closed", "uncertain"] | None = None
    summary: str = ""
    hours_text: str = ""
    parking_note: str = ""
    sightline_note: str = ""
    evidence_quote: str = ""
    source_url: str | None = None


class ScoringPoint(BaseModel):
    id: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    kind: Literal["viewpoint", "park_entrance"]
    travel_status: Literal["walkable", "drivable", "route_unavailable", "no_route_within_budget"]

    def observer(self) -> Observer:
        return Observer(self.latitude, self.longitude)

    def verification_checks(self) -> list[VerificationCheck]:
        checks: list[VerificationCheck] = ["event_time_access", "local_sightline"]
        if self.kind == "park_entrance":
            checks.append("observation_point")
        if self.travel_status == "drivable":
            checks.append("parking")
        elif self.travel_status != "walkable":
            checks.append("route")
        return checks


class ScoredSite(BaseModel):
    id: str
    status: Literal[
        "verified_open",
        "verified_closed",
        "needs_verification",
        "below_gain_threshold",
        "poor_viewing",
        "insufficient_data",
        "no_viewing_window",
    ]
    event: ViewingEvent | None = None
    score_gain: int | None = None
    next_checks: list[VerificationCheck] = Field(default_factory=list)
    evidence: list[SiteEvidenceNote] = Field(default_factory=list)


class BatchScore(BaseModel):
    status: Literal["ranked", "insufficient_baseline", "pass_unavailable"]
    home_event: ViewingEvent | None = None
    iss_epoch: datetime | None = None
    gain_must_exceed: int = _MIN_GAIN
    sites: list[ScoredSite] = Field(default_factory=list)


def _has_comparable_weather(event: ViewingEvent, *, require_skyglow: bool = False) -> bool:
    obs = event.observability
    if obs.score is None or obs.transparency_factor is None:
        return False
    return not require_skyglow or obs.skyglow_factor is not None


def _best_event(events: list[ViewingEvent], *, prefer_clear: bool) -> ViewingEvent | None:
    evidence_rank = {"unavailable": 0, "partial": 1, "complete": 2}
    return max(events, key=lambda event: (
        evidence_rank[event.observability.data_status],
        not prefer_clear or event.observability.poor_viewing_reason is None,
        event.observability.score if event.observability.score is not None else -1,
    ), default=None)


def _site_result(point: ScoringPoint, event: ViewingEvent | None, baseline: ViewingEvent) -> ScoredSite:
    if event is None:
        return ScoredSite(id=point.id, status="no_viewing_window")
    require_skyglow = baseline.observability.skyglow_factor is not None
    if not _has_comparable_weather(event, require_skyglow=require_skyglow):
        return ScoredSite(id=point.id, status="insufficient_data", event=event)
    gain = event.observability.score - baseline.observability.score
    if event.observability.poor_viewing_reason is not None:
        return ScoredSite(id=point.id, status="poor_viewing", event=event, score_gain=gain)
    if gain <= _MIN_GAIN:
        return ScoredSite(id=point.id, status="below_gain_threshold", event=event, score_gain=gain)
    return ScoredSite(
        id=point.id, status="needs_verification", event=event, score_gain=gain,
        next_checks=point.verification_checks(),
    )


def score_candidates(home: Observer, pass_start: AwareDatetime, points: list[ScoringPoint]) -> BatchScore:
    """Rank mapped coordinates before event-time access and travel checks."""
    if pass_start.utcoffset() is None:
        raise ValueError("Pass start must include a timezone")
    if len(points) > 12 or len({point.id for point in points}) != len(points):
        raise ValueError("Provide at most twelve uniquely identified candidates")
    anchor = pass_start.astimezone(timezone.utc)
    now = utc_now()
    batch = _load_iss_pass(anchor, now)
    if batch is None:
        return BatchScore(status="pass_unavailable")
    satellite, start, end = batch
    epoch = satellite.epoch.utc_datetime()
    observers = [home, *(point.observer() for point in points)]
    with closing(open_ephemeris()) as ephemeris:
        try:
            home_pass = _matching_iss_window(satellite, home, start, end, ephemeris, anchor, now)
            if home_pass is None:
                return BatchScore(status="pass_unavailable", iss_epoch=epoch)
            windows = [_eligible_iss_windows(satellite, home, max(now, home_pass.start), home_pass.end, ephemeris)]
            windows.extend(
                _eligible_iss_windows(satellite, observer, max(now, start), end, ephemeris)
                for observer in observers[1:]
            )
        except ValueError:
            return BatchScore(status="pass_unavailable", iss_epoch=epoch)
        if not windows[0]:
            return BatchScore(status="insufficient_baseline", iss_epoch=epoch)

        # Skip forecasts for sites with no geometric window, preserving the response index.
        active = [index for index, site_windows in enumerate(windows) if site_windows]
        active_windows = [window for index in active for window in windows[index]]
        try:
            forecasts = fetch_cloud_forecasts(
                [observers[index] for index in active],
                min(window.start for window in active_windows), max(window.end for window in active_windows),
            )
        except (ForecastUnavailableError, ForecastDataError):
            forecasts = [None] * len(active)

        best: list[ViewingEvent | None] = [None] * len(observers)
        for index, forecast in zip(active, forecasts, strict=True):
            observer = observers[index]
            skyglow = artificial_skyglow(observer) if forecast else None
            best[index] = _best_event([
                evaluate_window("ISS", window, observer, ephemeris, satellite, forecast, skyglow)
                for window in windows[index]
            ], prefer_clear=index != 0)

    baseline = best[0]
    if baseline is None or not _has_comparable_weather(baseline):
        return BatchScore(status="insufficient_baseline", home_event=baseline, iss_epoch=epoch)
    sites = [_site_result(point, event, baseline) for point, event in zip(points, best[1:], strict=True)]
    sites.sort(key=lambda site: (
        site.status != "needs_verification",
        site.score_gain is None,
        -(site.score_gain or 0),
        site.id,
    ))
    return BatchScore(status="ranked", home_event=baseline, iss_epoch=epoch, sites=sites)


def apply_evidence(batch: BatchScore, attempts: list) -> BatchScore:
    """Apply grounded evidence verdicts to filter closed sites and highlight verified openings."""
    if batch.status != "ranked" or not attempts:
        return batch
    by_site: dict[str, list[SiteEvidenceNote]] = {}
    for attempt in attempts:
        verdict = getattr(attempt, "verdict", None)
        fallback_url = str(attempt.sources[0].url) if getattr(attempt, "sources", None) else None
        note = SiteEvidenceNote(
            check=attempt.check,
            status=attempt.status,
            verdict_status=verdict.status if verdict else None,
            summary=verdict.summary if verdict else "",
            hours_text=getattr(verdict, "hours_text", "") if verdict else "",
            parking_note=getattr(verdict, "parking_note", "") if verdict else "",
            sightline_note=getattr(verdict, "sightline_note", "") if verdict else "",
            evidence_quote=verdict.evidence_quote if verdict else "",
            source_url=str(verdict.source_url) if verdict else fallback_url,
        )
        by_site.setdefault(attempt.candidate_id, []).append(note)

    updated: list[ScoredSite] = []
    for site in batch.sites:
        notes = by_site.get(site.id, [])
        if not notes or site.status != "needs_verification":
            updated.append(site.model_copy(update={"evidence": notes}) if notes else site)
            continue
        if any(note.status == "verified_closed" or note.verdict_status == "likely_closed" for note in notes):
            new_status = "verified_closed"
        elif any(note.status == "verified_open" or note.verdict_status == "likely_open" for note in notes):
            new_status = "verified_open"
        else:
            new_status = site.status
        updated.append(site.model_copy(update={"status": new_status, "evidence": notes}))

    status_order = {
        "verified_open": 0,
        "needs_verification": 1,
        "below_gain_threshold": 2,
        "poor_viewing": 3,
        "verified_closed": 4,
        "insufficient_data": 5,
        "no_viewing_window": 6,
    }
    updated.sort(key=lambda site: (
        status_order[site.status],
        site.score_gain is None,
        -(site.score_gain or 0),
        site.id,
    ))
    return batch.model_copy(update={"sites": updated})
