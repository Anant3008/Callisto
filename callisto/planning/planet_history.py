"""Match reviewed astronomy history to a local planet viewing event."""

from datetime import date
from os import getenv
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, TypeAdapter, ValidationError

from callisto.astronomy.orbit import Observer
from callisto.planning.highlights import HighlightSource, PlanetStory
from callisto.planning.nearby import _distance_km
from callisto.planning.tonight import TonightRequest, TonightResponse

_MAX_CATALOG_BYTES = 256 * 1024
_BUILTIN_CATALOG = Path(__file__).with_name("planet_history_catalog.json")


class ReviewedStory(PlanetStory):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_km: float = Field(default=25, gt=0, le=40)


_STORIES = TypeAdapter(list[ReviewedStory])
_PADUA = ReviewedStory(
    planet="Jupiter",
    place="Padua, Italy",
    latitude=45.4064,
    longitude=11.8768,
    occurred_on=date(1610, 1, 7),
    headline="The night Galileo turned his telescope to Jupiter",
    fact="On January 7, 1610, Galileo observed three points of light near Jupiter from Padua. "
         "Watching them on later nights revealed that they were moons.",
    line="In this corner of Italy, three pinpricks of light began to redraw the sky.",
    source=HighlightSource(
        url="https://www.jpl.nasa.gov/videos/whats-up-february-2010-galileos-first-telescopic-view-of-jupiter/",
        title="NASA JPL · Galileo’s first telescopic view of Jupiter",
    ),
)


def _builtin_catalog() -> list[ReviewedStory]:
    try:
        data = _BUILTIN_CATALOG.read_bytes()
        return [_PADUA, *_STORIES.validate_json(data)]
    except (OSError, ValidationError):
        return [_PADUA]


def _catalog() -> list[ReviewedStory]:
    stories = _builtin_catalog()
    path = getenv("CALLISTO_PLANET_HISTORY_CATALOG")
    if not path:
        return stories
    try:
        with Path(path).expanduser().open("rb") as handle:
            data = handle.read(_MAX_CATALOG_BYTES + 1)
        if len(data) <= _MAX_CATALOG_BYTES:
            return [*stories, *_STORIES.validate_json(data)]
    except (OSError, ValidationError):
        pass
    return stories


def match_stories(selection: TonightRequest, forecast: TonightResponse) -> list[PlanetStory]:
    zone = ZoneInfo(forecast.timezone)
    months = {(event.target, event.look_time.astimezone(zone).month) for event in forecast.events}
    origin = Observer(selection.latitude, selection.longitude)
    matches: dict[tuple[str, int], tuple[float, ReviewedStory]] = {}
    for story in _catalog():
        key = (story.planet, story.occurred_on.month)
        if key not in months:
            continue
        distance = _distance_km(origin, Observer(story.latitude, story.longitude))
        if distance <= story.radius_km and (key not in matches or distance <= matches[key][0]):
            matches[key] = (distance, story)
    return [PlanetStory.model_validate(story.model_dump()) for _, story in matches.values()]
