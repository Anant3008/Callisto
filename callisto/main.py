from typing import Literal

from fastapi import FastAPI

app = FastAPI(
    title="Callisto",
    description="Local night-sky and orbital event planning.",
    version="0.1.0",
)


@app.get("/healthz", tags=["system"])
def health() -> dict[str, Literal["ok"]]:
    return {"status": "ok"}
