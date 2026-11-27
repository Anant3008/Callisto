# Callisto

Callisto helps you decide what to look for in tonight’s sky, when to look, and whether a nearby site offers a better view. This first milestone starts with a FastAPI service and a reproducible local setup.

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

## Next milestone

Replay an ISS pass and one bright-planet observation using pinned orbital and ephemeris data. Verify the predicted observing window, direction, and elevation before adding forecast scoring.
