"""Developer preview for discovering and routing to unverified viewing sites."""

from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPException
from json import dumps, loads
from math import asin, atan2, cos, floor, hypot, isfinite, radians, sin, sqrt
from os import getenv
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, sleep
from typing import Literal
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

import httpx2
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter, ValidationError

from callisto.agents.site_evidence import (
    EvidenceAttempt, EvidenceRun, SiteSearchHints, eligible_tasks, investigate,
)
from callisto.astronomy.orbit import Observer
from callisto.planning.site_scoring import ScoringPoint, apply_evidence, score_candidates
from callisto.providers.celestrak import ResilientHTTPSHandler
from callisto.providers.groq_tavily_evidence import DEFAULT_MODEL as GROQ_MODEL, GroqTavilyEvidence
from callisto.providers.ollama_evidence import DEFAULT_MODEL as OLLAMA_MODEL, OllamaEvidence
from callisto.providers.openai_evidence import DEFAULT_MODEL as OPENAI_MODEL, OpenAIEvidence

_OVERPASS_URL = "https://maps.mail.ru/osm/tools/overpass/api/interpreter"
_OVERPASS_MIRRORS = (
    _OVERPASS_URL,
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
_HTTP_OPENER = build_opener(ResilientHTTPSHandler())
_ROUTER_URL = "https://routing.openstreetmap.de"
_ATTRIBUTION = "© OpenStreetMap contributors (https://www.openstreetmap.org/copyright)"
_USER_AGENT = "Callisto/0.1 (developer discovery preview)"
_EARTH_RADIUS_METERS = 6_371_008.8
_DEFAULT_RADIUS_METERS = 10_000
_MAX_RADIUS_METERS = 20_000
_DEFAULT_CELL_METERS = 500
_MIN_CELL_METERS = 100
_MAX_CELL_METERS = 2000
_NEAREST_CANDIDATES = 2
_MAX_PARK_ENTRANCES = 3
_SNAP_RADIUS_METERS = 40
_MAX_RESPONSE_BYTES = 8_000_000
_DENIED_ACCESS = {"private", "no", "permit", "customers"}
_AGENT_PROVIDERS = {
    "groq": (GroqTavilyEvidence, ("GROQ_API_KEY", "TAVILY_API_KEY"), GROQ_MODEL),
    "ollama": (OllamaEvidence, ("OLLAMA_API_KEY",), OLLAMA_MODEL),
    "openai": (OpenAIEvidence, ("OPENAI_API_KEY",), OPENAI_MODEL),
}
_DISCOVERY_CACHE_SECONDS = 3600
_DISCOVERY_DISK_TTL = timedelta(days=7)
_DISCOVERY_STALE_TTL = timedelta(days=30)
_EVIDENCE_DISK_TTL = timedelta(hours=12)
_DISCOVERY_CACHE_LIMIT = 64
_discovery_cache: dict[tuple, tuple[float, dict]] = {}
_discovery_lock = Lock()


@dataclass(frozen=True)
class Point:
    latitude: float
    longitude: float

    def __post_init__(self):
        if not (-90 <= self.latitude <= 90 and -180 <= self.longitude <= 180):
            raise ValueError("Latitude and longitude must be valid decimal degrees")

    def straight_line_meters(self, other: "Point") -> float:
        first_lat, second_lat = radians(self.latitude), radians(other.latitude)
        delta_lon = radians(other.longitude - self.longitude)
        half_chord = hypot(
            sin((second_lat - first_lat) / 2),
            sqrt(cos(first_lat) * cos(second_lat)) * sin(delta_lon / 2),
        )
        return 2 * _EARTH_RADIUS_METERS * asin(min(1.0, half_chord))

    def osrm_coordinates(self) -> str:
        return f"{self.longitude},{self.latitude}"

    def search_cell(self, origin: "Point", cell_meters: int) -> tuple[int, int]:
        start, end = radians(origin.latitude), radians(self.latitude)
        delta_lon = radians(self.longitude - origin.longitude)
        bearing = atan2(
            sin(delta_lon) * cos(end),
            cos(start) * sin(end) - sin(start) * cos(end) * cos(delta_lon),
        )
        distance = origin.straight_line_meters(self)
        return floor(distance * sin(bearing) / cell_meters), floor(distance * cos(bearing) / cell_meters)


class MapElement(BaseModel):
    type: Literal["node", "way"]
    id: int
    tags: dict[str, str] = Field(default_factory=dict)
    lat: float | None = None
    lon: float | None = None
    nodes: list[int] = Field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://www.openstreetmap.org/{self.type}/{self.id}"

    @property
    def restricted(self) -> bool:
        return bool(_DENIED_ACCESS.intersection((self.tags.get("access"), self.tags.get("foot"))))

    @property
    def access_tags(self) -> dict[str, str]:
        keys = ("access", "access:conditional", "foot", "foot:conditional", "opening_hours")
        return {key: self.tags[key] for key in keys if key in self.tags}


class MapResponse(BaseModel):
    elements: list[MapElement]
    remark: str | None = None


@dataclass(frozen=True)
class Entrance:
    node: MapElement
    point: Point

    def evidence(self) -> dict:
        return {
            "url": self.node.url,
            "access_tags": self.node.access_tags,
            "latitude": self.point.latitude,
            "longitude": self.point.longitude,
        }


@dataclass(frozen=True)
class Candidate:
    name: str
    kind: Literal["viewpoint", "park_entrance"]
    point: Point
    node: MapElement
    park: MapElement | None = None
    alternate_entrances: tuple[Entrance, ...] = ()

    def preview(
        self, origin: Point, router: "Router", walking_budget_minutes: int, driving_budget_minutes: int,
    ) -> dict:
        primary = Entrance(self.node, self.point)
        entrances = (primary, *self.alternate_entrances)
        selected = primary
        travel_status, walking, driving = _travel_options(
            router, origin, selected.point, walking_budget_minutes, driving_budget_minutes,
        )
        if travel_status not in ("walkable", "drivable"):
            for entrance in self.alternate_entrances:
                status, foot, car = _travel_options(
                    router, origin, entrance.point, walking_budget_minutes, driving_budget_minutes,
                )
                if status in ("walkable", "drivable"):
                    selected, travel_status, walking, driving = entrance, status, foot, car
                    break
                if status == "route_unavailable" and travel_status == "no_route_within_budget":
                    selected, travel_status, walking, driving = entrance, status, foot, car
        mapped_site = self.park or selected.node
        return {
            "id": mapped_site.url,
            "name": self.name,
            "kind": self.kind,
            "latitude": selected.point.latitude,
            "longitude": selected.point.longitude,
            "straight_line_meters": round(origin.straight_line_meters(selected.point)),
            "access_status": "unverified",
            "search_hints": SiteSearchHints.from_map_tags(mapped_site.tags).model_dump(),
            "map_point": {"url": selected.node.url, "access_tags": selected.node.access_tags},
            "park": {"url": self.park.url, "access_tags": self.park.access_tags} if self.park else None,
            "alternate_entrances": [entrance.evidence() for entrance in entrances if entrance != selected],
            "travel_status": travel_status,
            "walking_route": walking,
            "driving_route": driving,
            "parking_status": "unverified" if travel_status == "drivable" else None,
        }


def _travel_options(
    router: "Router", origin: Point, destination: Point, walking_minutes: int, driving_minutes: int,
) -> tuple[str, dict, dict | None]:
    walking = router.route(origin, destination, "foot")
    if walking["status"] == "routed":
        walking["within_walking_budget"] = walking["seconds"] <= 60 * walking_minutes
    if walking.get("within_walking_budget"):
        return "walkable", walking, None
    if walking["status"] == "unavailable":
        return "route_unavailable", walking, None

    driving = router.route(origin, destination, "car")
    if driving["status"] == "routed":
        driving["within_driving_budget"] = driving["seconds"] <= 60 * driving_minutes
    if driving.get("within_driving_budget"):
        return "drivable", walking, driving
    status = "route_unavailable" if driving["status"] == "unavailable" else "no_route_within_budget"
    return status, walking, driving


class DiscoveryUnavailable(Exception):
    pass


def _get_json(
    url: str, parameters: dict[str, str], *, allow_bad_request: bool = False, timeout: int = 15,
) -> dict:
    request = Request(f"{url}?{urlencode(parameters)}", headers={"User-Agent": _USER_AGENT})
    try:
        try:
            response = _HTTP_OPENER.open(request, timeout=timeout)
        except HTTPError as exc:
            if not allow_bad_request or exc.code != 400:
                exc.close()
                raise
            response = exc
        with response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise ValueError("Response exceeded its size limit")
        data = loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object")
        return data
    except (OSError, HTTPException, ValueError) as exc:
        raise DiscoveryUnavailable(str(exc)) from exc


def _query_overpass(query: str, overpass_url: str) -> MapResponse:
    mirrors = _OVERPASS_MIRRORS if overpass_url == _OVERPASS_URL else (overpass_url,)
    last_error: DiscoveryUnavailable | None = None
    for mirror in mirrors:
        try:
            mapped = MapResponse.model_validate(_get_json(mirror, {"data": query}, timeout=15))
        except DiscoveryUnavailable as exc:
            last_error = exc
            continue
        except ValidationError as exc:
            last_error = DiscoveryUnavailable("Invalid Overpass response")
            continue
        if mapped.remark:
            last_error = DiscoveryUnavailable(f"Incomplete Overpass response: {mapped.remark}")
            continue
        return mapped
    assert last_error is not None
    raise last_error


def _map_candidates(
    origin: Point, radius_meters: int, overpass_url: str, excluded_entrances: frozenset[int] = frozenset(),
) -> list[Candidate]:
    around = f"around:{radius_meters},{origin.latitude},{origin.longitude}"
    query = (
        '[out:json][timeout:12];'
        f'way["leisure"="park"]["name"]({around})->.parks;'
        '(.parks;node(w.parks)["entrance"];node(w.parks)["barrier"="gate"];'
        f'node["tourism"="viewpoint"]({around}););out body;'
    )
    mapped = _query_overpass(query, overpass_url)

    points = {}
    for element in mapped.elements:
        if element.type == "node" and not element.restricted and element.id not in excluded_entrances:
            if element.lat is not None and element.lon is not None:
                try:
                    point = Point(element.lat, element.lon)
                except ValueError:
                    continue
                if origin.straight_line_meters(point) <= radius_meters:
                    points[element.id] = (element, point)

    viewpoints = {
        node.id: Candidate(node.tags.get("name") or "Mapped viewpoint", "viewpoint", point, node)
        for node, point in points.values()
        if node.tags.get("tourism") == "viewpoint"
    }
    candidates = list(viewpoints.values())
    for park in mapped.elements:
        if park.type != "way" or park.restricted or not park.tags.get("name"):
            continue
        entrances = [
            Entrance(*points[node_id]) for node_id in dict.fromkeys(park.nodes)
            if node_id in points and _is_entrance(points[node_id][0])
        ]
        if entrances:
            entrances.sort(key=lambda item: (origin.straight_line_meters(item.point), item.node.id))
            primary = entrances[0]
            candidates.append(Candidate(
                park.tags["name"], "park_entrance", primary.point, primary.node, park,
                tuple(entrances[1:_MAX_PARK_ENTRANCES]),
            ))
    return sorted(candidates, key=lambda item: (origin.straight_line_meters(item.point), item.node.id))


def _is_entrance(node: MapElement) -> bool:
    entrance = node.tags.get("entrance")
    if entrance in {"no", "exit", "emergency"}:
        return False
    return entrance is not None or node.tags.get("barrier") == "gate"


def _route(origin: Point, destination: Point, mode: Literal["foot", "car"]) -> dict:
    coordinates = f"{origin.osrm_coordinates()};{destination.osrm_coordinates()}"
    endpoint = f"{_ROUTER_URL}/routed-{mode}/route/v1/driving/{coordinates}"
    params = {"overview": "false", "radiuses": f"{_SNAP_RADIUS_METERS};{_SNAP_RADIUS_METERS}"}
    try:
        data = _get_json(endpoint, params, allow_bad_request=True)
        if data.get("code") in ("NoRoute", "NoSegment"):
            return {"status": "no_route"}
        if data.get("code") != "Ok":
            return {"status": "unavailable"}
        route = data["routes"][0]
        seconds, meters = route["duration"], route["distance"]
        if all(type(value) in (int, float) and isfinite(value) and value >= 0 for value in (seconds, meters)):
            return {"status": "routed", "seconds": seconds, "meters": meters}
    except (DiscoveryUnavailable, IndexError, KeyError, TypeError, OverflowError):
        pass
    return {"status": "unavailable"}


class Router:
    def __init__(self) -> None:
        self.next_request_at = 0.0

    def route(self, origin: Point, destination: Point, mode: Literal["foot", "car"]) -> dict:
        sleep(max(0.0, self.next_request_at - monotonic()))
        self.next_request_at = monotonic() + 1
        return _route(origin, destination, mode)


def _shortlist(
    candidates: list[Candidate], origin: Point, cell_meters: int, radius_meters: int,
) -> tuple[list[Candidate], int]:
    cells = {}
    for candidate in candidates:
        cell = candidate.point.search_cell(origin, cell_meters)
        # Candidates arrive in nearest-first order. Prefer a viewing point over a park gate.
        if cell not in cells or (cells[cell].kind == "park_entrance" and candidate.kind == "viewpoint"):
            cells[cell] = candidate

    remaining = sorted(cells.values(), key=lambda candidate: origin.straight_line_meters(candidate.point))
    selected = remaining[:_NEAREST_CANDIDATES]
    del remaining[:_NEAREST_CANDIDATES]
    for reach in (radius_meters / 3, radius_meters * 2 / 3, radius_meters, radius_meters):
        # Sample intermediate distances so the shortlist does not crowd the outer edge.
        within_reach = [c for c in remaining if origin.straight_line_meters(c.point) <= reach]
        pool = within_reach or remaining
        if not pool:
            break
        candidate = max(pool, key=lambda c: min(
            c.point.straight_line_meters(point) for point in (origin, *(site.point for site in selected))
        ))
        remaining.remove(candidate)
        selected.append(candidate)
    return selected, len(cells)


def _disk_cache_read(path: Path, ttl: timedelta) -> dict | None:
    try:
        age = datetime.now(timezone.utc) - datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if not timedelta(0) <= age <= ttl:
            return None
        data = loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _disk_cache_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(dumps(payload, ensure_ascii=False))
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _discovery_disk_path(origin: Point, radius_meters: int, cell_meters: int,
                         walking_minutes: int, driving_minutes: int,
                         excluded_entrances: frozenset[int]) -> Path:
    root = Path(getenv("CALLISTO_DISCOVERY_CACHE", "~/.cache/callisto/discovery")).expanduser()
    key = dumps({
        "lat": round(origin.latitude, 3),
        "lon": round(origin.longitude, 3),
        "radius": radius_meters,
        "cell": cell_meters,
        "walk": walking_minutes,
        "drive": driving_minutes,
        "excluded": sorted(excluded_entrances),
    }, sort_keys=True)
    digest = sha256(key.encode("utf-8")).hexdigest()[:20]
    return root / f"{digest}.json"


def _evidence_disk_path(candidate_id: str, check: str, observing_day: str) -> Path:
    root = Path(getenv("CALLISTO_SITE_EVIDENCE_CACHE", "~/.cache/callisto/site_evidence")).expanduser()
    digest = sha256(f"{candidate_id}|{check}|{observing_day}".encode("utf-8")).hexdigest()[:20]
    return root / f"{digest}.json"


def discover_shortlist(
    origin: Point,
    *,
    radius_meters: int = _DEFAULT_RADIUS_METERS,
    cell_meters: int = _DEFAULT_CELL_METERS,
    walking_minutes: int = 30,
    driving_minutes: int = 30,
    overpass_url: str = _OVERPASS_URL,
    excluded_entrances: frozenset[int] = frozenset(),
    use_cache: bool = False,
) -> dict:
    cache_key = (
        round(origin.latitude, 3), round(origin.longitude, 3),
        radius_meters, cell_meters, walking_minutes, driving_minutes,
        overpass_url, tuple(sorted(excluded_entrances)),
    )
    disk_path = (
        _discovery_disk_path(origin, radius_meters, cell_meters, walking_minutes, driving_minutes, excluded_entrances)
        if use_cache and overpass_url == _OVERPASS_URL else None
    )
    if use_cache:
        with _discovery_lock:
            entry = _discovery_cache.get(cache_key)
            if entry is not None and entry[0] > monotonic():
                return entry[1]
        if disk_path is not None:
            cached = _disk_cache_read(disk_path, _DISCOVERY_DISK_TTL)
            if cached is not None:
                with _discovery_lock:
                    _discovery_cache[cache_key] = (monotonic() + _DISCOVERY_CACHE_SECONDS, cached)
                return cached

    try:
        candidates = _map_candidates(origin, radius_meters, overpass_url, excluded_entrances)
    except DiscoveryUnavailable:
        if disk_path is not None:
            stale = _disk_cache_read(disk_path, _DISCOVERY_STALE_TTL)
            if stale is not None:
                return stale
        raise
    shortlist, cell_count = _shortlist(candidates, origin, cell_meters, radius_meters)
    router = Router()
    previews = [
        candidate.preview(origin, router, walking_minutes, driving_minutes)
        for candidate in shortlist
    ]
    payload = {
        "attribution": _ATTRIBUTION,
        "map_edit_url": "https://www.openstreetmap.org/fixthemap",
        "routing_source": "FOSSGIS OSRM pedestrian and car profiles",
        "search_radius_meters": radius_meters,
        "search_cell_meters": cell_meters,
        "discovered_candidates": len(candidates),
        "occupied_search_cells": cell_count,
        "walking_budget_minutes": walking_minutes,
        "driving_budget_minutes": driving_minutes,
        "candidates": previews,
    }
    if use_cache:
        with _discovery_lock:
            _discovery_cache.pop(cache_key, None)
            if len(_discovery_cache) >= _DISCOVERY_CACHE_LIMIT:
                del _discovery_cache[next(iter(_discovery_cache))]
            _discovery_cache[cache_key] = (monotonic() + _DISCOVERY_CACHE_SECONDS, payload)
        if disk_path is not None:
            try:
                _disk_cache_write(disk_path, payload)
            except OSError:
                pass
    return payload


def run_site_evidence(
    scoring,
    previews: list[dict],
    *,
    provider_name: str | None = None,
    adaptive: bool | None = None,
    use_cache: bool = False,
) -> EvidenceRun:
    name = (provider_name or getenv("CALLISTO_AGENT_PROVIDER", "openai")).strip().lower()
    if name not in _AGENT_PROVIDERS:
        raise ValueError(f"CALLISTO_AGENT_PROVIDER must be one of: {', '.join(_AGENT_PROVIDERS)}")
    tasks = eligible_tasks(scoring, previews)
    if not tasks:
        return investigate(tasks, None)

    cached_attempts: list[EvidenceAttempt] = []
    remaining_tasks = []
    if use_cache:
        for task in tasks:
            day_str = task.window_start.astimezone(timezone.utc).date().isoformat()
            cached = _disk_cache_read(_evidence_disk_path(task.candidate_id, task.check, day_str), _EVIDENCE_DISK_TTL)
            if cached is not None:
                try:
                    cached_attempts.append(EvidenceAttempt.model_validate(cached))
                    continue
                except ValidationError:
                    pass
            remaining_tasks.append(task)
    else:
        remaining_tasks = tasks

    if not remaining_tasks:
        return EvidenceRun(status="finished", attempts=cached_attempts)

    provider_cls, key_names, default_model = _AGENT_PROVIDERS[name]
    api_keys = [getenv(key_name, "").strip() for key_name in key_names]
    use_adaptive = adaptive if adaptive is not None else all(api_keys)
    required_keys = api_keys[1:] if name == "groq" and not use_adaptive else api_keys
    if not all(required_keys):
        return (
            EvidenceRun(status="finished", attempts=cached_attempts)
            if cached_attempts else investigate(remaining_tasks, None)
        )

    model = getenv("CALLISTO_AGENT_MODEL", "").strip() or default_model
    with httpx2.Client(timeout=20.0) as client:
        run = investigate(remaining_tasks, provider_cls(client, *api_keys, model=model), adaptive=use_adaptive)
    if use_cache:
        task_days = {
            (task.candidate_id, task.check): task.window_start.astimezone(timezone.utc).date().isoformat()
            for task in remaining_tasks
        }
        for attempt in run.attempts:
            if attempt.status in ("verified_open", "verified_closed", "needs_review"):
                day_str = task_days.get((attempt.candidate_id, attempt.check))
                if day_str:
                    try:
                        _disk_cache_write(
                            _evidence_disk_path(attempt.candidate_id, attempt.check, day_str),
                            attempt.model_dump(mode="json"),
                        )
                    except OSError:
                        pass
    return EvidenceRun(status=run.status, attempts=[*cached_attempts, *run.attempts])


def discover_and_score(
    origin: Point, pass_start: AwareDatetime, *, include_agent: bool = True, use_cache: bool = True,
) -> dict:
    result = dict(discover_shortlist(origin, use_cache=use_cache))
    points = [
        ScoringPoint(
            id=preview["id"],
            kind=preview["kind"], latitude=preview["latitude"], longitude=preview["longitude"],
            travel_status=preview["travel_status"],
        )
        for preview in result["candidates"]
    ]
    scoring = score_candidates(Observer(origin.latitude, origin.longitude), pass_start, points)
    if include_agent:
        evidence = run_site_evidence(scoring, result["candidates"], use_cache=use_cache)
        scoring = apply_evidence(scoring, evidence.attempts)
        result["agent_evidence"] = evidence.model_dump(mode="json")
    result["iss_scoring"] = scoring.model_dump(mode="json")
    return result


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("latitude", type=float)
    parser.add_argument("longitude", type=float)
    parser.add_argument("--radius-meters", type=int, default=_DEFAULT_RADIUS_METERS,
                        choices=range(1, _MAX_RADIUS_METERS + 1),
                        metavar=f"1-{_MAX_RADIUS_METERS}")
    parser.add_argument("--cell-meters", type=int, default=_DEFAULT_CELL_METERS,
                        choices=range(_MIN_CELL_METERS, _MAX_CELL_METERS + 1),
                        metavar=f"{_MIN_CELL_METERS}-{_MAX_CELL_METERS}")
    parser.add_argument("--walking-minutes", type=int, default=30, choices=range(1, 121), metavar="1-120")
    parser.add_argument("--driving-minutes", type=int, default=30, choices=range(1, 121), metavar="1-120")
    parser.add_argument("--overpass-url", default=_OVERPASS_URL)
    parser.add_argument("--exclude-entrance", type=int, action="append", default=[], metavar="OSM_NODE_ID",
                        help="Skip an entrance confirmed closed or unusable for this visit. Repeat as needed.")
    parser.add_argument("--pass-start", help="ISO 8601 start of a selected ISS pass, including its UTC offset")
    parser.add_argument("--agent", action="store_true", help="Look up source leads for eligible sites")
    parser.add_argument("--adaptive", action="store_true", help="Use model-selected lookup order with --agent")
    args = parser.parse_args()
    provider_name = getenv("CALLISTO_AGENT_PROVIDER", "openai").strip().lower()
    if args.adaptive and not args.agent:
        parser.error("--adaptive requires --agent")
    if args.agent and not args.pass_start:
        parser.error("--agent requires --pass-start")
    if args.agent and provider_name not in _AGENT_PROVIDERS:
        parser.error(f"CALLISTO_AGENT_PROVIDER must be one of: {', '.join(_AGENT_PROVIDERS)}")
    try:
        origin = Point(args.latitude, args.longitude)
        pass_start = TypeAdapter(AwareDatetime).validate_python(args.pass_start) if args.pass_start else None
    except ValidationError:
        parser.error("--pass-start must be an ISO 8601 timestamp with a timezone")
    except ValueError as exc:
        parser.error(str(exc))
    try:
        result = discover_shortlist(
            origin,
            radius_meters=args.radius_meters,
            cell_meters=args.cell_meters,
            walking_minutes=args.walking_minutes,
            driving_minutes=args.driving_minutes,
            overpass_url=args.overpass_url,
            excluded_entrances=frozenset(args.exclude_entrance),
        )
    except DiscoveryUnavailable as exc:
        parser.exit(1, f"Map discovery unavailable: {exc}\n")

    if pass_start is not None:
        points = [
            ScoringPoint(
                id=preview["id"],
                kind=preview["kind"], latitude=preview["latitude"], longitude=preview["longitude"],
                travel_status=preview["travel_status"],
            )
            for preview in result["candidates"]
        ]
        scoring = score_candidates(Observer(origin.latitude, origin.longitude), pass_start, points)
        if args.agent:
            evidence = run_site_evidence(
                scoring, result["candidates"], provider_name=provider_name, adaptive=args.adaptive,
            )
            scoring = apply_evidence(scoring, evidence.attempts)
            result["agent_evidence"] = evidence.model_dump(mode="json")
        result["iss_scoring"] = scoring.model_dump(mode="json")
    print(dumps(result, ensure_ascii=False, indent=2))
